// Why an OAuth sign-in ended back at the login page, in the user's terms.
//
// `_oauth_failure` redirects to `/login?error=<slug>` for EVERY provider
// failure — a browser is mid-navigation, so JSON would strand it — and until
// now nothing read the parameter. The invitee landed on a login page they
// could not use, with no explanation and no idea what to do next.
//
// Resend makes that routine rather than rare: rotating a token mid-flow is
// exactly the case where somebody who did nothing wrong ends up here.
//
// A sibling of `inviteErrors.ts` and tested like it, rather than inline in the
// page: the security story leans on `invite_required` being both refused AND
// explained, and an untested string map is where the explanation half rots.

/** Closed today, and the fallback is what keeps it honest tomorrow: a new
 * `Refuse` code on the server would otherwise render a blank page. */
const MESSAGES: Record<string, string> = {
	invite_required:
		'That invitation link is no longer valid. If an administrator resent your ' +
		'invitation, use the link in the most recent email. Otherwise ask them to ' +
		'invite you again.',
	// Deliberately ONE message for two situations — "you were never invited" and
	// "your invitation was reissued while you were signing in". `/invites/probe`
	// gives no oracle either, and splitting them here would invent a distinction
	// the server refuses to make.
	invite_email_mismatch:
		'That invitation is for a different email address. Sign in with the account ' +
		'it was sent to, or accept the invitation with a password instead.',
	not_approved:
		"The account you chose isn't approved for this portal. Sign in again and pick the " +
		'account with the email address your invitation was sent to.',
	domain_not_allowed: 'Accounts on that email domain are not permitted here.',
	no_verified_email:
		'Your provider did not share a verified email address. Verify your address ' +
		'with them, or accept your invitation with a password instead.',
	account_disabled: 'That account is disabled. An administrator can re-enable it.',
	// After a round trip to a third-party consent screen, "expired" is the honest
	// word — but note it also covers an invitation reissued mid-flow, which is
	// why the sentence does not promise that retrying always works.
	invalid_state:
		'That sign-in attempt is no longer valid — it may have taken too long, or ' +
		'your invitation may have been reissued while you were signing in. Start ' +
		'again, using the most recent email if you were invited.',
	cross_site_start: 'Sign-in has to start from this page. Use the buttons below.',
	binding_mismatch: 'That sign-in was started in a different browser session. Try again here.',
	provider_mismatch: 'That sign-in did not match the provider it was started with. Try again.',
	unknown_provider: 'That sign-in provider is not available on this deployment.',
	exchange_failed: 'The sign-in provider did not complete the exchange. Try again in a moment.',
	invalid_id_token: 'The sign-in provider returned something this deployment could not verify.'
};

const GITHUB_PRIMARY = ' On GitHub, that address must be your primary verified email.';

export function oauthFailureMessage(
	slug: string | null | undefined,
	provider?: string | null
): string | null {
	if (!slug) return null;
	const message = MESSAGES[slug] ?? 'That sign-in could not be completed. Try again.';
	return slug === 'not_approved' && provider === 'github' ? message + GITHUB_PRIMARY : message;
}
