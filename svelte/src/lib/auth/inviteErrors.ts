// Why an invite probe or accept failed, in the user's terms.
//
// A 403 is the ORIGIN GUARD refusing a request that did not come from the
// deployment's configured base URL (127.0.0.1 instead of localhost is enough).
// The invitation is perfectly good: reported as "not valid", it would send the
// user to ask for a replacement, which fails identically, forever.
//
// 503 is the third distinct case: auth is configured but its store is
// unreachable. That is wait-and-retry, not a dead invitation.

import * as m from '#lib/paraglide/messages.js';

export function inviteFailureMessage(status: number | undefined, origin: string): string {
	if (status === 403) return m.invite_wrong_origin({ origin });
	// No answer at all: nothing is known about the invitation.
	if (status === undefined) return m.invite_unreachable();
	if (status === 503) return m.invite_unavailable();
	// The fourth case has no distinct status and never will: `/invites/probe`
	// answers one 404 shape for expired, revoked, redeemed and unknown, so there
	// is no oracle — which is right, and which means a superseded link is
	// indistinguishable here from a dead one. Since a resend rotates the token
	// and leaves the recipient holding two mails that look alike, the sentence
	// has to name that possibility even though the server cannot confirm it.
	return m.invite_invalid();
}
