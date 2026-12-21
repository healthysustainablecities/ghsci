// Why an invite probe or accept failed, in the user's terms.
//
// Extracted from the page so it can be tested, because conflating these costs
// an evening of someone's life: a 403 is the ORIGIN GUARD refusing a request
// that did not come from the deployment's configured base URL — the invitation
// is perfectly good — but reported as "not valid" it sends the user to ask for
// a replacement token, which fails identically, forever. Opening the app on
// 127.0.0.1 when it is configured for localhost is enough to trigger it, and
// nothing on screen said so.
//
// 503 is the third distinct case: auth is configured but its store is
// unreachable. That is wait-and-retry, not a dead invitation.

export function inviteFailureMessage(status: number | undefined, origin: string): string {
	if (status === 403) {
		return (
			`This page was opened at ${origin}, which is not the address this ` +
			'deployment is configured for, so the server refused the request. Open the ' +
			'same link on the configured address (an administrator can confirm it) and ' +
			'try again — your invitation is fine.'
		);
	}
	if (status === undefined) {
		// No answer at all: nothing is known about the invitation.
		return 'Could not reach the server. Check your connection, then open the invitation link again.';
	}
	if (status === 503) {
		return 'Sign-in is temporarily unavailable. Try again in a moment.';
	}
	// The fourth case has no distinct status and never will: `/invites/probe`
	// answers one 404 shape for expired, revoked, redeemed and unknown, so there
	// is no oracle — which is right, and which means a superseded link is
	// indistinguishable here from a dead one. Since a resend rotates the token
	// and leaves the recipient holding two mails that look alike, the sentence
	// has to name that possibility even though the server cannot confirm it.
	return (
		'This invite is not valid. It may have expired or already been used — or ' +
		'it may have been replaced: if an administrator resent your invitation, ' +
		'use the link in the most recent email.'
	);
}
