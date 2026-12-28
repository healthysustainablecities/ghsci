// Why an OAuth sign-in ended back at the login page, in the user's terms.
//
// `_oauth_failure` redirects to `/login?error=<slug>` for EVERY provider
// failure: a browser is mid-navigation, so JSON would strand it. Somebody who did
// nothing wrong can end up here, when a resend rotates their token mid-flow.

import * as m from '#lib/paraglide/messages.js';

/** Closed today, and the fallback is what keeps it honest tomorrow: a new
 * `Refuse` code on the server would otherwise render a blank page. */
const MESSAGES: Record<string, () => string> = {
	invite_required: m.login_oauth_invite_required,
	// Deliberately ONE message for two situations — "you were never invited" and
	// "your invitation was reissued while you were signing in". `/invites/probe`
	// gives no oracle either, and splitting them here would invent a distinction
	// the server refuses to make.
	invite_email_mismatch: m.login_oauth_invite_mismatch,
	not_approved: m.login_oauth_not_approved,
	domain_not_allowed: m.login_oauth_domain,
	no_verified_email: m.login_oauth_no_email,
	account_disabled: m.login_oauth_disabled,
	// After a round trip to a third-party consent screen, "expired" is the honest
	// word — but note it also covers an invitation reissued mid-flow, which is
	// why the sentence does not promise that retrying always works.
	invalid_state: m.login_oauth_invalid_state,
	cross_site_start: m.login_oauth_cross_site,
	binding_mismatch: m.login_oauth_binding,
	provider_mismatch: m.login_oauth_provider_mismatch,
	unknown_provider: m.login_oauth_unknown_provider,
	exchange_failed: m.login_oauth_exchange,
	invalid_id_token: m.login_oauth_id_token
};

export function oauthFailureMessage(
	slug: string | null | undefined,
	provider?: string | null
): string | null {
	if (!slug) return null;
	if (slug === 'not_approved' && provider === 'github') return m.login_oauth_not_approved_github();
	return (MESSAGES[slug] ?? m.login_oauth_failed)();
}
